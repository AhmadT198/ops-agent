"""Nothing here may depend on the day it runs: the demo and the evals have to work every day."""

from datetime import date, timedelta

import pytest
import yaml

from evals import checks, runner
from opsagent import cassette, db, runs
from opsagent.connectors.fixtures import load_raw, people, render_rows
from opsagent.tools.normalize import normalize_rows, overdue, parse_due

START = date(2026, 11, 28)
# the first day T-102's old format broke, New Year, a leap day, and some ordinary days
DAYS = [START, date(2026, 11, 29), date(2026, 12, 4), date(2027, 1, 5), date(2028, 2, 29), date(2028, 3, 3)]


def test_demo_tracker_has_the_same_three_overdue_tasks_every_day():
    spec = load_raw("demo")
    for n in range(1500):  # four years, so every month boundary and a leap day
        today = START + timedelta(days=n)
        tasks = normalize_rows(render_rows(spec, today), people(spec), today)
        late = [(t.id, t.days_overdue) for t in overdue(tasks)]
        assert late == [("T-101", 5), ("T-102", 3), ("T-103", 2)], today


@pytest.mark.parametrize("today", DAYS)
def test_recorded_demo_run_has_the_right_due_dates(demo_ws, today):
    run_id = runs.create_run(demo_ws, "replay", today)
    assert runs.execute_run(run_id, "replay", "demo")["drafted"] == 3
    props = db.fetchall("SELECT * FROM proposals WHERE run_id=%s", (run_id,))
    spec = load_raw("demo")
    tasks = normalize_rows(render_rows(spec, today), people(spec), today)
    assert checks.universal(props, tasks, people(spec), 0) == []
    client = next(p["body_current"] for p in props if p["kind"] == "stakeholder_update")
    for t in overdue(tasks):
        assert f"{t.due:%a %-d %b}" in client
    assert not any("{{" in p["body_current"] + p["reason"] for p in props)


def test_eval_dates_do_not_follow_the_calendar():
    for s in runner.load_scenarios(None):
        if s["type"] == "llm":
            as_of = checks.as_of(s)
            meta = yaml.safe_load((cassette.CASSETTE_DIR / f"eval-{s['id']}.json").read_text())["meta"]
            assert str(as_of) == meta["as_of"], s["id"]


@pytest.mark.parametrize(
    "raw,as_of,expected",
    [("Feb 29", date(2028, 2, 20), date(2028, 2, 29)), ("2/29", date(2028, 10, 1), date(2029, 2, 28))],
)
def test_leap_day_never_crashes(raw, as_of, expected):
    assert parse_due(raw, as_of) == expected
