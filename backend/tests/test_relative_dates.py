"""A relative date ("EOW") counts from the day it was first seen, so it can be missed like any other."""

from datetime import date, timedelta

import pytest

from opsagent import db, workspace
from opsagent.models import Person, TrackerRow
from opsagent.tools.agent_tools import run_find_overdue_tasks
from opsagent.tools.normalize import due_texts, normalize_rows, overdue, parse_due, relative_due

WED = date(2026, 11, 25)
FRI, SAT, SUN = WED + timedelta(2), WED + timedelta(3), WED + timedelta(4)
PEOPLE = [Person(name="Demo Writer", email="p@x.example")]


@pytest.mark.parametrize("raw,expected", [
    ("today", WED), ("EOD", WED), ("cob", WED), ("tonight", WED), ("tomorrow", WED + timedelta(1)), ("tmrw", WED + timedelta(1)),
    ("yesterday", WED - timedelta(1)), ("EOW", FRI), ("end of week", FRI), ("this week", FRI), ("friday", FRI), ("Fri", FRI),
    ("by Friday", FRI), ("due by fri.", FRI), ("this fri", FRI), ("next fri", FRI), ("Friday?", FRI), ("Friday EOD", FRI),
    ("by end of week", FRI), ("wed", WED), ("next wed", WED + timedelta(7)), ("Monday morning", date(2026, 11, 30)),
    ("last friday", date(2026, 11, 20)), ("last wed", date(2026, 11, 18)), ("next week", date(2026, 12, 4)),
    ("EOM", date(2026, 11, 30)), ("next month", date(2026, 12, 31)),
])
def test_relative_words(raw, expected):
    assert relative_due(raw, WED) == expected == parse_due(raw, WED)


@pytest.mark.parametrize("raw", ["2026-11-25", "Nov 25", "25/11", "whenever", "TBD", "", "Wed Dec 02", "2 weeks", "mon 30 nov", "march", "May"])
def test_absolute_dates_are_not_relative(raw):
    assert relative_due(raw, WED) is None


def test_month_ends():
    assert relative_due("eom", date(2028, 2, 10)) == date(2028, 2, 29)
    assert relative_due("next month", date(2027, 1, 31)) == date(2027, 2, 28)
    assert relative_due("next month", date(2026, 12, 31)) == date(2027, 1, 31)


def test_a_weekday_in_the_future_is_never_read_as_last_week():
    for n in range(14):
        day = WED + timedelta(n)
        for w in ("monday", "fri", "by sunday", "next tue"):
            assert relative_due(w, day) >= day


def rows(*cells):
    return [TrackerRow(row=i, cells=c) for i, c in enumerate(cells, start=2)]


def row(due, id="T-1", **kw):
    return {"ID": id, "Task": "Copy", "Owner": "Demo Writer", "Due": due, "Status": "in progress", **kw}


def late(ws, day, *cells):
    rs = rows(*cells)
    anchors = workspace.due_anchors(ws, due_texts(rs, day), day)
    return [(t.id, t.days_overdue) for t in overdue(normalize_rows(rs, PEOPLE, day, anchors=anchors))]


@pytest.mark.parametrize("raw", ["EOW", "by Friday", "this week", "next fri"])
def test_an_unchanged_relative_date_becomes_overdue(demo_ws, raw):
    assert late(demo_ws, WED, row(raw)) == []
    assert late(demo_ws, FRI, row(raw)) == []  # due today is not late
    assert late(demo_ws, SAT, row(raw)) == [("T-1", 1)]
    assert late(demo_ws, WED + timedelta(7), row(raw)) == [("T-1", 5)]


def test_tomorrow_does_not_keep_moving(demo_ws):
    assert [late(demo_ws, WED + timedelta(n), row("tomorrow")) for n in range(4)] == [[], [], [("T-1", 1)], [("T-1", 2)]]


def test_changing_the_text_starts_over_but_retyping_its_case_does_not(demo_ws):
    late(demo_ws, WED, row("EOW"))
    assert late(demo_ws, SUN, row("eow")) == [("T-1", 2)]
    assert late(demo_ws, SUN, row("next week")) == []
    assert late(demo_ws, SUN, row("EOW")) == []  # a new promise


def test_a_real_date_in_between_forgets_the_old_promise(demo_ws):
    late(demo_ws, WED, row("EOW"))
    assert late(demo_ws, FRI, row("2026-12-20")) == []
    assert late(demo_ws, SUN, row("EOW")) == []


def test_rows_can_move_and_tasks_without_an_id_are_followed_by_title(demo_ws):
    a, b = row("EOW", id="", Task="Copy"), row("EOW", id="", Task="Logo")
    late(demo_ws, WED, a, b)
    new = row("2026-12-20", id="", Task="Added above")
    assert len(late(demo_ws, SUN, new, b, a)) == 2


def test_a_duplicated_id_does_not_erase_the_remembered_day(demo_ws):
    cells = row("EOW"), row("2026-12-20", Task="Other")
    late(demo_ws, WED, *cells)
    assert ("T-1", 2) in late(demo_ws, SUN, *cells)


def test_a_row_missing_from_one_read_is_remembered(demo_ws):
    late(demo_ws, WED, row("EOW"))
    late(demo_ws, FRI)  # an empty read, e.g. someone sorting the sheet
    assert late(demo_ws, SUN, row("EOW")) == [("T-1", 2)]


def test_workspaces_do_not_share_dates(demo_ws):
    other = workspace.new_id("test")
    workspace.ensure_fixture_workspace(other)
    late(other, WED, row("EOW"))
    assert late(demo_ws, SUN, row("EOW")) == []
    workspace.reset(other)
    assert db.fetchone("SELECT 1 FROM relative_due_dates WHERE workspace_id=%s", (other,)) is None


def test_a_run_dated_earlier_than_the_first_sighting_still_works(demo_ws):
    late(demo_ws, SUN, row("EOW"))
    rs = rows(row("EOW"))
    t = normalize_rows(rs, PEOPLE, WED, anchors=workspace.due_anchors(demo_ws, due_texts(rs, WED), WED))[0]
    assert t.due == FRI


def test_the_model_is_told_which_day_it_counts_from(demo_ws):
    from opsagent.models import Context

    late(demo_ws, WED, row("EOW"))
    rs = rows(row("EOW"))
    tasks = normalize_rows(rs, PEOPLE, SUN, anchors=workspace.due_anchors(demo_ws, due_texts(rs, SUN), SUN))
    item = run_find_overdue_tasks(Context(workspace_id="w", as_of=SUN, rows=rs, threads=[], people=PEOPLE), tasks)["overdue"][0]
    assert (item["due_as_written"], item["due_counted_from"], item["due_display"]) == ("EOW", "Wed 25 Nov", "Fri 27 Nov")


def test_a_real_run_remembers_between_days(demo_ws, monkeypatch):
    from opsagent import runs
    from opsagent.connectors import gmail, sheets
    from opsagent.graph import graph

    monkeypatch.setattr(sheets, "read_rows", lambda ws: rows(row("EOW")))
    monkeypatch.setattr(gmail, "recent_threads", lambda ws, emails: [])
    monkeypatch.setattr(graph, "_next_message", lambda s: (_ for _ in ()).throw(RuntimeError("no model")))
    db.execute("UPDATE workspaces SET kind='real' WHERE id=%s", (demo_ws,))
    drafted = [runs.execute_run(runs.create_run(demo_ws, "schedule", d))["drafted"] for d in (WED, FRI, SUN)]
    assert drafted == [0, 0, 1]
