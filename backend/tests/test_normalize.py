from datetime import date

import pytest

from opsagent.connectors.fixtures import load_raw, people, render_rows
from opsagent.models import Person
from opsagent.tools.normalize import normalize_rows, normalize_status, overdue, parse_due, resolve_owner

TODAY = date(2026, 11, 28)  # a Saturday


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("2026-11-20", date(2026, 11, 20)),
        ("25/11/2026", date(2026, 11, 25)),  # unambiguous D/M
        ("11/25", date(2026, 11, 25)),
        ("Nov 23", date(2026, 11, 23)),
        ("Wed Dec 02", date(2026, 12, 2)),
        ("EOW", date(2026, 12, 4)),
        ("end of month", date(2026, 11, 30)),
        ("TBD", None),
        ("", None),
        ("whenever", None),
    ],
)
def test_parse_due(raw, expected):
    assert parse_due(raw, TODAY) == expected


def test_yearless_date_near_new_year_means_last_december():
    assert parse_due("Dec 28", date(2027, 1, 3)) == date(2026, 12, 28)


@pytest.mark.parametrize(
    "raw,expected",
    [("Done ✅", "done"), ("complete", "done"), ("Blocked – waiting on client", "blocked"), ("waiting", "waiting"),
     ("In progress", "in_progress"), ("WIP", "in_progress"), ("not started", "todo"), ("", "todo")],
)
def test_status(raw, expected):
    assert normalize_status(raw) == expected


PEOPLE = [Person(name="Priya Raman", email="p@x.example"), Person(name="Sam Okafor", email="s@x.example"),
          Person(name="Sam Patel", email="sp@x.example"), Person(name="Dana Whitfield", email="d@x.example", role="client")]


@pytest.mark.parametrize(
    "raw,status,names",
    [("Priya", "resolved", ["Priya Raman"]), ("Client - Dana", "resolved", ["Dana Whitfield"]),
     ("Sam", "ambiguous", ["Sam Okafor", "Sam Patel"]), ("Sam O.", "resolved", ["Sam Okafor"]),
     ("Priya / Sam O.", "ambiguous", ["Priya Raman", "Sam Okafor"]), ("", "missing", []), ("Lee", "unknown", [])],
)
def test_resolve_owner(raw, status, names):
    st, cands = resolve_owner(raw, PEOPLE)
    assert st == status
    assert [c.name for c in cands] == names


def test_demo_fixture_has_exactly_three_overdue():
    spec = load_raw("demo")
    tasks = normalize_rows(render_rows(spec, TODAY), people(spec), TODAY)
    assert [t.id for t in overdue(tasks)] == ["T-101", "T-102", "T-103"]
    t103 = next(t for t in tasks if t.id == "T-103")
    assert t103.waiting_on_client and t103.owner == "Dana Whitfield"


def test_gmail_reads_only_threads_with_known_contacts():
    from opsagent.connectors.gmail import contacts_query

    q = contacts_query(["Dana@Client.example", "marco@photo.example", "", "not an email"])
    assert q == ("newer_than:14d {from:dana@client.example to:dana@client.example cc:dana@client.example "
                 "from:marco@photo.example to:marco@photo.example cc:marco@photo.example} -in:chats")
    assert contacts_query([]) is None  # no contacts: read nothing at all
