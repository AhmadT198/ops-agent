"""Due dates as people really type them. The bar: never a wrong date. Unread is fine, a person is told.

`READ` must be read, `UNREAD` must not be: each has a date in it, but not clearly one, or none at all."""

from datetime import date

import pytest

from opsagent.models import Person, TrackerRow
from opsagent.tools.agent_tools import needs_attention
from opsagent.tools.normalize import dates_written, due_texts, infer_date_order, normalize_rows, parse_due

WED = date(2026, 12, 23)


def D(month: int, day: int, year: int = 2026) -> date:
    return date(year, month, day)


READ = {
    D(12, 18): ["Dec 18", "18 Dec", "18th of December", "Dec. 18th", "December 18, 2026", "18-Dec-26", "18/12/26", "18.12.2026",
                "2026/12/18", "20261218", "12-18", "Fri 18 Dec", "Friday, Dec 18", "Dec 18 5pm", "Dec 18 EOD", "2026-12-18 17:00",
                "2026-12-18T00:00:00Z", "by Dec 18", "due 18 Dec", "Dec 18?", "~Dec 18", "Dec 18 (tentative)", "Dec 18 - confirmed",
                "dec18", "18dec", "DEC 18", "✅ Dec 18", "Fri 12/18", "12/18 EOD", "18 Dec 2026", "Dec 18 '26"],
    D(12, 20): ["Dec 18-20", "Dec 18 - 20", "18-20 Dec"],
    D(12, 25): ["EOW", "EOD Friday", "Friday EOD"],
    D(12, 28): ["Monday"],
    D(12, 29): ["next Tues"],
    D(12, 18, 2025): ["12/18/2025", "Dec 18 2025"],
}
UNREAD = [
    # no single day
    "18", "1", "2026", "December", "Jan", "may", "Dec 2026", "Q1", "Q4 2026", "Week 52", "wk of Dec 14", "week of 14 Dec",
    "mid December", "mid-Dec", "early Jan", "late Dec", "end of Dec", "Dec 18 or 19", "Dec 18-26", "Dec 18 / Dec 28",
    "Dec 18 → Jan 5", "Dec 18 -> Dec 28", "was Dec 18, now Dec 28", "moved to Dec 28", "Dec 18 (moved to Dec 28)", "not Dec 18",
    # not a date
    "5pm", "10:30", "10.30", "v2", "2 weeks", "in 3 days", "46374", "46374.0", "after launch", "ASAP", "asap!!", "overdue",
    "TBD (Dec?)", "ask Demo Customer", "n/a", "done", "Xmas", "before Christmas", "Phase 2", "12 pages",
    # a slip, or impossible
    "Dce 18", "Decmber 18", "31/11/2026", "Feb 30", "Dec 18 2062", "Mon Dec 18", "13/13",
]


@pytest.mark.parametrize("raw,expected", [(r, d) for d, texts in READ.items() for r in texts])
def test_a_clear_date_is_read(raw, expected):
    assert parse_due(raw, WED) == expected


@pytest.mark.parametrize("raw", UNREAD)
def test_an_unclear_date_is_never_guessed(raw):
    assert parse_due(raw, WED) is None


def _tasks(*dues, status="in progress", picked=None):
    rows = [TrackerRow(row=i + 2, cells={"ID": f"T-{i}", "Task": "X", "Owner": "Demo Writer", "Due": d, "Status": status}) for i, d in enumerate(dues)]
    return normalize_rows(rows, [Person(name="Demo Writer", email="p@x.example")], WED, picked=picked)


def test_day_or_month_first_is_not_guessed_without_a_sign_of_it():
    assert [t.due for t in _tasks("5/11", "6/6")] == [None, D(6, 6)]
    assert [t.due for t in _tasks("5/11", "25/11")] == [D(11, 5), D(11, 25)]
    assert infer_date_order([TrackerRow(row=2, cells={"Due": "25/11"}), TrackerRow(row=3, cells={"Due": "11/25"})]) == ""


@pytest.mark.parametrize("status", ["not started", "waiting", "in progress", "something odd"])
def test_an_unread_date_is_flagged_whatever_the_status(status):
    (t,) = _tasks("moved to Dec 28", status=status)
    assert any("unreadable" in p for p in needs_attention(t))


def test_no_date_yet_on_work_that_has_not_started_is_not_a_problem():
    for t in _tasks("", "TBD", "n/a", "—", status="todo"):
        assert needs_attention(t) == []


def test_eod_friday_counts_from_the_day_it_was_typed():
    rows = [TrackerRow(row=2, cells={"ID": "T-1", "Task": "X", "Due": "EOD Friday"})]
    assert due_texts(rows, WED) == {"T-1": "EOD Friday"}


@pytest.mark.parametrize("raw,expected", [
    ("was Dec 18, now Dec 28", [D(12, 18), D(12, 28)]), ("Dec 18 → Jan 5", [D(12, 18), D(1, 5, 2027)]), ("Dec 18 or 19", [D(12, 18), D(12, 19)]),
    ("Decmber 18", [D(12, 18)]), ("Dce 18", [D(12, 18)]), ("moved to 28 Dec", [D(12, 28)]), ("12/18 -> 12/28", [D(12, 18), D(12, 28)]),
    ("orig. 12/18, rev. 12/29", [D(12, 18), D(12, 29)]), ("from 12/18 to 2026-12-28", [D(12, 18), D(12, 28)]),
    ("18 Dec, now 28 Dec", [D(12, 18), D(12, 28)]), ("Dec 18, now 28 Dec", [D(12, 18), D(12, 28)]),
    ("was 18 Dec, now 28 Dec", [D(12, 18), D(12, 28)]), ("originally 18 Dec, moved to 5 Jan 2027", [D(12, 18), D(1, 5, 2027)]),
    ("was Fri Dec 18, now Mon Dec 28", [D(12, 18), D(12, 28)]),
    # something about time is left over, so these dates may not be the whole story
    ("Dec 18 → 28", []), ("Dec 18, now Friday", []), ("Dec 18, now January", []), ("Dec 18, then EOW", []), ("wk of Dec 14", []),
    ("week of 14 Dec", []), ("Dec 18-26", []), ("Mon Dec 18", []), ("was Dec 18, now Tue Dec 28", []), ("Feb 30, now Mar 2", []),
    ("2 days after Dec 18", []), ("Dec 18, 2 reviews left", []), ("Dec 18, now 5/11", []),
    ("5/11 or 6/11", []), ("mid December", []), ("Q1", []), ("in 3 days", []), ("18", []), ("Phase 2", []), ("Feb 30", []),
])
def test_the_dates_a_text_mentions(raw, expected):
    assert dates_written(raw, WED) == expected
